import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './approval-workflow-dialog';
import type { ApprovalWorkflowDialog } from './approval-workflow-dialog';

describe('ApprovalWorkflowDialog', () => {
  let fetchStub: sinon.SinonStub;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
    fetchStub = sinon.stub(window, 'fetch');
  });

  afterEach(() => {
    fetchStub.restore();
    localStorage.clear();
  });

  for (const denied of ['users', 'teams']) {
    it(
      'keeps the other approvers available without view_' + denied,
      async () => {
        fetchStub.callsFake(async (url: string) => {
          if (String(url).includes('/' + denied + '?'))
            return Response.json({}, { status: 403 });
          return Response.json({
            advanced_approvals: true,
            users: [{ id: 'person', username: 'Me' }],
            teams: [{ id: 'team', name: 'Review' }],
          });
        });
        const el = await fixture<ApprovalWorkflowDialog>(
          html`<approval-workflow-dialog open></approval-workflow-dialog>`
        );
        await waitUntil(() =>
          el.shadowRoot!.textContent!.includes('view_' + denied)
        );
        const other = denied === 'users' ? 'teams' : 'users';
        const field = el.shadowRoot!.querySelector('notify-recipients-field')!;
        expect(field[other]).to.have.length(1);
        expect(field[denied]).to.be.empty;
      }
    );
  }

  it('saves only the account intent field from the route', async () => {
    fetchStub.callsFake(
      async (url: string, init?: RequestInit) =>
        new Response(
          JSON.stringify(
            url.toString().includes('governance-defaults')
              ? {
                  defaults: init?.body
                    ? JSON.parse(String(init.body))
                    : { justification_mode: 'optional' },
                }
              : []
          )
        )
    );
    const el = await fixture(
      html`<approval-workflow-dialog
        open
        .viewer=${{
          id: 'member',
          account_id: 'account',
          permissions: ['view_policies', 'manage_policies'],
        }}
      ></approval-workflow-dialog>`
    );
    const field = el.shadowRoot!.querySelector('approval-intent-setting');
    expect(field).to.exist;
    await waitUntil(() => !!field!.shadowRoot?.querySelector('sl-select'));
    const select = field!.shadowRoot!.querySelector('sl-select')!;
    expect(select.value).to.equal('optional');
    select.value = 'required';
    select.dispatchEvent(new Event('sl-change'));
    await field!.updateComplete;
    // Choosing is a draft: the account changes on its own button only.
    expect(
      fetchStub.getCalls().some((c) => c.args[1]?.method === 'PATCH')
    ).to.equal(false);
    field!
      .shadowRoot!.querySelector<HTMLElement>('sl-button[data-confirm]')!
      .click();
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((c) => c.args[1]?.body === '{"justification_mode":"required"}')
    );
  });
  it('explains the inclusive threshold and preserves the zero endpoint', async () => {
    fetchStub.resolves(new Response('{}'));
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{ advanced_approvals: true }}
      ></approval-workflow-dialog>`
    );
    (el as any)._approvalType = 'ai_driven';
    (el as any)._aiConfidenceThreshold = 0.8;
    await el.updateComplete;
    const slider = el.shadowRoot!.querySelector('sl-range') as any;
    expect(slider).to.exist;
    expect(el.shadowRoot!.textContent).to.include('At or above 80%');
    expect(el.shadowRoot!.textContent).not.to.include('always escalate');
    slider.value = 0;
    slider.dispatchEvent(new Event('sl-input', { bubbles: true }));
    await el.updateComplete;
    expect((el as any)._aiConfidenceThreshold).to.equal(0);
    expect(el.shadowRoot!.textContent).to.include('At or above 0%');
    slider.value = 100;
    slider.dispatchEvent(new Event('sl-input', { bubbles: true }));
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.include('At or above 100%');
  });

  it('shows Slack, Mattermost, and Webhook in OSS mode', async () => {
    const el = (await fixture(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{}}
      ></approval-workflow-dialog>`
    )) as ApprovalWorkflowDialog;
    await el.updateComplete;

    const options = Array.from(
      el.shadowRoot!.querySelectorAll('sl-option')
    ).map((option) => option.getAttribute('value'));

    expect(options).to.include('standard');
    expect((el as any)._closeOnDecline).to.be.true;
    expect(el.shadowRoot!.textContent).to.include(
      'One denial closes the request'
    );
    const help = el.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(help).to.include('each status check wait up to 40 seconds');
    expect(help).to.include('the agent must keep checking');
    expect(options).to.include('slack');
    expect(options).to.include('mattermost');
    expect(options).to.include('teams');
    expect(options).to.include('webhook');
    expect(options).to.not.include('ai_driven');
  });

  it('normalises legacy approval_type="manual" to "standard" when populating the form', async () => {
    const el = (await fixture(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{}}
        .policy=${
          {
            id: 'wf-legacy',
            name: 'Default Approval Workflow',
            approval_type: 'manual',
            is_default: true,
          } as any
        }
      ></approval-workflow-dialog>`
    )) as ApprovalWorkflowDialog;
    await el.updateComplete;

    expect((el as any)._name).to.equal('Default Approval Workflow');
    // The dialog dropdown only knows "standard" / "slack" / "mattermost" /
    // "webhook" / "ai_driven", so the legacy "manual" value (the older
    // synonym for in-UI human approval) must be coerced to "standard" or
    // the type field renders blank.
    expect((el as any)._approvalType).to.equal('standard');
    expect((el as any)._closeOnDecline).to.be.false;
  });

  it('binds the approver notify field to user and team ids', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL) =>
        new Response(
          JSON.stringify(
            String(input).includes('configuration-capabilities')
              ? { advanced_approvals: true }
              : {}
          )
        )
    );

    const el = (await fixture(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{ advanced_approvals: true }}
      ></approval-workflow-dialog>`
    )) as ApprovalWorkflowDialog;

    await (el as any)._loadData();
    // Complete the account capability lookup before setting fixture users/teams.
    (el as any)._users = [
      { id: 'user-1', username: 'alice', email: 'alice@example.com' },
      { id: 'user-2', username: 'bob', email: 'bob@example.com' },
    ];
    (el as any)._teams = [{ id: 'team-1', name: 'platform' }];
    (el as any)._approverUserIds = ['user-1'];
    (el as any)._approverTeamIds = ['team-1'];
    (el as any)._approvalType = 'standard';
    (el as any).requestUpdate();
    await el.updateComplete;

    const notifyField = el.shadowRoot!.querySelector(
      'notify-recipients-field'
    ) as HTMLElement & { userIds: string[]; teamIds: string[] };
    expect(notifyField.userIds).to.deep.equal(['user-1']);
    expect(notifyField.teamIds).to.deep.equal(['team-1']);

    notifyField.dispatchEvent(
      new CustomEvent('notify-recipients-change', {
        bubbles: true,
        composed: true,
        detail: {
          userIds: ['user-2'],
          teamIds: ['team-1'],
          customEmails: [],
        },
      })
    );
    expect((el as any)._approverUserIds).to.deep.equal(['user-2']);
    expect((el as any)._approverTeamIds).to.deep.equal(['team-1']);
  });

  it('loads connected Slack destinations only when the route dialog opens', async () => {
    fetchStub.callsFake(
      async () => new Response(JSON.stringify({ connections: [] }))
    );
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog></approval-workflow-dialog>`
    );
    const requests = () =>
      fetchStub
        .getCalls()
        .filter(({ args }) =>
          String(args[0]).endsWith('/api/v1/chat/connections')
        );
    expect(requests()).to.have.length(0);
    el.open = true;
    await el.updateComplete;
    await waitUntil(() => requests().length === 1);
  });

  it('starts on Deny and saves an explicit timeout approval', async () => {
    fetchStub.callsFake(async () => new Response('{}', { status: 200 }));
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog .open=${true}></approval-workflow-dialog>`
    );
    const timeout = el.shadowRoot!.querySelector(
      'sl-select[label="If nobody answers in time"]'
    ) as HTMLElement & { value: string };
    expect(timeout.value).to.equal('decline');
    timeout.value = 'approve';
    timeout.dispatchEvent(new Event('sl-change', { bubbles: true }));
    Object.assign(el, { _name: 'Shell review', _approvalType: 'standard' });
    await (el as any)._handleSave();
    const call = fetchStub
      .getCalls()
      .find(
        ({ args }) =>
          String(args[0]).endsWith('/api/v1/approval-routes') &&
          args[1]?.method === 'POST'
      );
    expect(call).to.exist;
    expect(JSON.parse(call!.args[1].body).timeout_decision).to.equal('approve');
  });

  it('resolves a saved Slack workspace and channel on the first open', async () => {
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/chat/connections')) {
        return Response.json({
          connections: [
            {
              id: 'workspace',
              provider: 'slack',
              enabled: true,
              name: 'Example workspace',
            },
          ],
        });
      }
      if (url.includes('/slack-channels?')) {
        expect(url).to.include('selected_channel=CSAVED');
        return Response.json({
          channels: [{ id: 'CSAVED', name: 'approvals' }],
          next_cursor: '',
        });
      }
      return Response.json({});
    });
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog
        .open=${true}
        .policy=${{
          id: 'workflow',
          name: 'Review',
          approval_type: 'standard',
          channel_configs: {
            slack_bot: {
              connection_id: 'workspace',
              channel_id: 'CSAVED',
              dms: false,
            },
          },
        }}
      ></approval-workflow-dialog>`
    );
    const selectedLabel = (label: string) =>
      el
        .shadowRoot!.querySelector(`sl-select[label="${label}"]`)
        ?.shadowRoot?.querySelector<HTMLInputElement>('.select__display-input')
        ?.value;
    await waitUntil(
      () =>
        selectedLabel('Slack workspace') === 'Example workspace' &&
        selectedLabel('Slack channel') === '#approvals'
    );
  });

  it('saves both Slack channel and DM destinations on a human workflow', async () => {
    fetchStub.callsFake(async () => new Response('{}', { status: 200 }));
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{}}
      ></approval-workflow-dialog>`
    );
    await el.updateComplete;
    const wake = el.shadowRoot!.querySelector<HTMLInputElement>('[data-wake]')!;
    expect(wake.checked).to.equal(true);
    wake.checked = false;
    wake.dispatchEvent(new CustomEvent('sl-change'));
    Object.assign(el, {
      _name: 'Human review',
      _approvalType: 'slack_bot',
      _slackConnections: [
        { id: 'workspace', provider: 'slack', enabled: true },
      ],
      _slackId: 'workspace',
      _slackChannel: 'CEXAMPLE',
      _slackChannels: [{ id: 'CEXAMPLE', name: 'reviews' }],
      _slackDms: true,
    });
    await (el as any)._handleSave();
    const call = fetchStub
      .getCalls()
      .find(
        ({ args }) =>
          String(args[0]).endsWith('/api/v1/approval-routes') &&
          args[1]?.method === 'POST'
      );
    expect(call).to.exist;
    const body = JSON.parse(call!.args[1].body);
    expect(body.approval_type).to.equal('standard');
    expect(body.wake_after_approval).to.equal(false);
    expect(body.channel_configs.slack_bot).to.deep.equal({
      connection_id: 'workspace',
      channel_id: 'CEXAMPLE',
      channel_name: 'reviews',
      dms: true,
    });
  });
  it('removes the saved webhook when a route moves to the Slack bot', async () => {
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog
        .policy=${{
          id: 'route-1',
          name: 'Reviews',
          approval_type: 'slack',
          approval_config: { webhook_url: '••••••••' },
        }}
      ></approval-workflow-dialog>`
    );
    await el.updateComplete;
    Object.assign(el as any, {
      open: true,
      _name: 'Reviews',
      _approvalType: 'slack_bot',
      _slackConnections: [
        { id: 'workspace', provider: 'slack', enabled: true },
      ],
      _slackId: 'workspace',
      _slackDms: true,
    });
    await (el as any)._handleSave();
    const call = fetchStub
      .getCalls()
      .find(({ args }) => args[1]?.method === 'PUT');
    // Leaving the key out would keep the saved address.
    expect(JSON.parse(call!.args[1].body).approval_config).to.deep.equal({
      webhook_url: null,
    });
  });
  it('submits webhook_url for Slack approval routes', async () => {
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        const method = (init?.method || 'GET').toUpperCase();

        if (url.endsWith('/api/v1/approval-routes') && method === 'POST') {
          return new Response(
            JSON.stringify({
              id: 'workflow-1',
              account_id: 'account-1',
              name: 'Slack approvals',
              approval_type: 'slack',
              approval_mode: 'standard',
              is_default: false,
              async_approval_enabled: false,
            }),
            {
              status: 201,
              headers: { 'Content-Type': 'application/json' },
            }
          );
        }

        return new Response(JSON.stringify({ detail: 'Unhandled request' }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );

    const el = (await fixture(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{}}
      ></approval-workflow-dialog>`
    )) as ApprovalWorkflowDialog;
    await el.updateComplete;

    (el as any)._name = 'Slack approvals';
    (el as any)._approvalType = 'slack';
    (el as any)._webhookUrl = 'https://hooks.slack.com/services/test';
    (el as any)._channel = '#approvals';

    await (el as any)._handleSave();

    const createCall = fetchStub.getCalls().find((call) => {
      const url = String(call.args[0]);
      const method = String(
        (call.args[1] as RequestInit | undefined)?.method || 'GET'
      ).toUpperCase();
      return url.endsWith('/api/v1/approval-routes') && method === 'POST';
    });

    expect(createCall).to.exist;

    const body = JSON.parse(
      (createCall!.args[1] as RequestInit).body as string
    );
    expect(body.approval_type).to.equal('slack');
    expect(body.channel).to.equal('#approvals');
    expect(body.approval_config.webhook_url).to.equal(
      'https://hooks.slack.com/services/test'
    );
  });
  it('keeps single-person workflow controls when cloud Free installs advanced plugins', async () => {
    fetchStub.callsFake(
      async () =>
        new Response(
          JSON.stringify({
            advanced_approvals: false,
            single_user_approvals: true,
          })
        )
    );
    const el = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog
        .open=${true}
        .features=${{ advanced_approvals: true }}
      ></approval-workflow-dialog>`
    );
    await waitUntil(() => fetchStub.called);
    await el.updateComplete;
    expect(el.shadowRoot!.textContent).to.include(
      'One person decides each request.'
    );
    expect(el.shadowRoot!.querySelector('notify-recipients-field')).to.not
      .exist;
    expect((el as any)._hasAdvancedApprovals()).to.equal(false);
  });
});
