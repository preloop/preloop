import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { memberToken } from '../test-helpers/member-token';
import './approval-workflow-dialog';
import type {
  ApprovalWorkflow,
  ApprovalWorkflowDialog,
} from './approval-workflow-dialog';

const saved: ApprovalWorkflow = {
  id: 'route-one',
  name: 'Team lead',
  approval_type: 'standard',
  timeout_seconds: 300,
  timeout_decision: 'decline',
};

describe('Approval route · what a person typed', () => {
  let current: ApprovalWorkflow;
  let routing: (body: { revision?: string }) => Response | Promise<Response>;
  let sent: { revision?: string; settings: { name: string } }[];

  beforeEach(() => {
    localStorage.setItem('accessToken', memberToken(1));
    current = saved;
    sent = [];
    routing = (body) =>
      Response.json(
        body.revision
          ? saved
          : {
              id: 'route-one',
              name: 'Route',
              revision: 'reviewed',
              rules: [],
              used: 0,
              timeout: 300,
              required: 1,
              unanswered: 'Deny',
            }
      );
    sinon.stub(window, 'fetch').callsFake(async (url, init) => {
      const { pathname } = new URL(String(url), location.origin);
      if (pathname.endsWith('/routing')) {
        const body = JSON.parse(String(init?.body));
        sent.push(body);
        return routing(body);
      }
      if (pathname.endsWith('/approval-routes/route-one'))
        return Response.json(current);
      return Response.json({});
    });
  });
  afterEach(() => {
    sinon.restore();
    localStorage.clear();
    sessionStorage.clear();
    document.querySelectorAll('sl-alert').forEach((alert) => alert.remove());
  });

  const mount = async (
    policy: ApprovalWorkflow | null = null
  ): Promise<ApprovalWorkflowDialog> => {
    const node = await fixture<ApprovalWorkflowDialog>(
      html`<approval-workflow-dialog
        open
        reviewed
        .policy=${policy}
      ></approval-workflow-dialog>`
    );
    await waitUntil(() => !primary(node).disabled || !policy);
    return node;
  };
  const primary = (node: ApprovalWorkflowDialog) =>
    node.shadowRoot!.querySelector<HTMLElement & { disabled: boolean }>(
      'sl-dialog > [slot=footer] sl-button[variant=primary]'
    )!;
  const field = (node: ApprovalWorkflowDialog, label: string) =>
    node.shadowRoot!.querySelector<HTMLInputElement>(
      `[aria-label="${label}"]`
    )!;
  const type = async (
    node: ApprovalWorkflowDialog,
    text: string,
    label = 'Description'
  ): Promise<void> => {
    field(node, label).value = text;
    field(node, label).dispatchEvent(new CustomEvent('sl-input'));
    await node.updateComplete;
  };
  const press = async (node: ApprovalWorkflowDialog): Promise<void> => {
    await waitUntil(() => !primary(node).disabled);
    primary(node).click();
    await node.updateComplete;
  };

  it('allows the saved short window only while unchanged', async () => {
    current = { ...saved, timeout_seconds: 90 };
    const node = await mount(current);
    await type(node, 'New description');
    await press(node);
    await waitUntil(() => sent.length === 1);
    expect(sent[0].settings).to.include({ timeout_seconds: 90 });
  });

  it('keeps the draft on Escape and never the webhook address', async () => {
    const node = await mount();
    await type(node, 'For exports');
    const select = field(node, 'Approval type');
    select.value = 'webhook';
    select.dispatchEvent(new CustomEvent('sl-change'));
    await node.updateComplete;
    const url = 'https://example.test/hook/abc123';
    const webhook = [...node.shadowRoot!.querySelectorAll('sl-input')].at(-1)!;
    webhook.value = url;
    webhook.dispatchEvent(new CustomEvent('sl-input'));
    await node.updateComplete;
    expect(Object.values(sessionStorage).join()).to.include('For exports');
    expect(Object.values(sessionStorage).join()).not.to.include('hook/abc');
    node
      .shadowRoot!.querySelector('sl-dialog')!
      .dispatchEvent(
        new CustomEvent('sl-request-close', { detail: { source: 'keyboard' } })
      );
    node.open = false;
    await node.updateComplete;
    node.open = true;
    await node.updateComplete;
    expect(field(node, 'Description').value).to.equal('For exports');
    expect(
      node.shadowRoot!.querySelector('[data-draft-notice]')!.textContent
    ).to.include('Enter them again');
  });

  it('stays on the review when a save gets no answer', async () => {
    const node = await mount(saved);
    await type(node, 'For exports');
    await press(node);
    await waitUntil(() => !!node.shadowRoot!.querySelector('.routing-preview'));
    routing = () => Promise.reject(new TypeError('Failed to fetch'));
    await press(node);
    await waitUntil(() =>
      node.shadowRoot!.textContent!.includes('Preloop did not answer')
    );
    const text = node.shadowRoot!.textContent!;
    expect(text).not.to.include('Failed to fetch');
    expect(node.shadowRoot!.querySelector('.routing-preview')).to.exist;
  });

  it('shows a route somebody else saved beside the draft', async () => {
    const node = await mount(saved);
    await type(node, 'For exports');
    current = { ...saved, name: 'Their name' };
    await press(node);
    const conflict = (): HTMLElement | null =>
      node.shadowRoot!.querySelector('[data-conflict]');
    await waitUntil(() => !!conflict());
    expect(sent).to.be.empty;
    expect(conflict()!.textContent).to.include('Their name');
    expect(conflict()!.textContent).to.include('For exports');
    conflict()!.querySelector<HTMLElement>('[data-keep-mine]')!.click();
    await node.updateComplete;
    await press(node);
    await waitUntil(() => sent.length === 1);
    expect(sent[0].settings.name).to.equal('Team lead');
  });
});
