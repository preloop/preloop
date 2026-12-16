import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import sinon from 'sinon';
import {
  EffectiveAccessPreview,
  type EffectiveAccess,
} from './effective-access-preview';
import { ConnectedMcpClients } from './connected-mcp-clients';
import './connected-mcp-clients';
import {
  resetConsolePreferencesForTest,
  setNewConsoleForTest,
} from '../utils/console-preferences';

const held: EffectiveAccess = {
  outcome: 'approval_required',
  scope: 'proposed',
  controlling: {
    key: 'policy',
    label: 'Policy',
    outcome: 'approval',
    detail: 'Large GBP refunds need approval',
  },
  stages: [
    {
      key: 'membership',
      label: 'Client',
      outcome: 'pass',
      detail: 'Signed in',
    },
    {
      key: 'policy',
      label: 'Policy',
      outcome: 'approval',
      detail: 'Large GBP refunds need approval',
    },
  ],
  assignments: [
    {
      source: 'member',
      label: 'janedoe',
      tool_set_id: 'set-1',
      tool_set_name: 'Payments',
      inherited: true,
      proposed: false,
    },
  ],
  credential: {
    preloop: 'Client sign-in (OAuth)',
    upstream: { mode: 'member', auth_type: 'oauth' },
  },
  approval_route: { workflow_id: 'wf-1', workflow_name: 'Finance review' },
  unknowns: ['The upstream service applies its own permissions.'],
};

describe('effective-access-preview', () => {
  afterEach(() => {
    resetConsolePreferencesForTest();
    sinon.restore();
    localStorage.removeItem('accessToken');
  });

  it('previews composed properties and labels a proposal as unsaved', async () => {
    localStorage.setItem('accessToken', 'test');
    const bodies: Record<string, unknown>[] = [];
    sinon.stub(window, 'fetch').callsFake(async (_url, init) => {
      bodies.push(JSON.parse(init!.body as string));
      return new Response(JSON.stringify(held));
    });
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'client', id: 'user-1:desk' }}
        .toolId=${'server-1/refund'}
        .toolSetId=${'set-1'}
        .arguments=${{ amount_minor: 10000, currency: 'GBP' }}
        .proposed=${{
          name: 'Payments',
          slug: 'payments',
          description: '',
          enabled: true,
          include_builtins: false,
          members: [],
        }}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-outcome]') !== null);
    expect(bodies[0]).to.deep.include({
      subject: { kind: 'client', id: 'user-1:desk' },
      tool_id: 'server-1/refund',
      tool_set_id: 'set-1',
      assign: false,
    });
    const text = root.textContent ?? '';
    expect(text).to.contain('Approval required');
    expect(text).to.contain('Proposed change, not saved');
    expect(text).not.to.contain('Saved scope');
    expect(text).to.contain('inherited from member janedoe');
    expect(text).to.contain('Personal connection (oauth)');
    expect(text).to.contain('Finance review');
    expect(root.querySelector('form')).to.equal(null);
  });

  it('never shows a green result when the server cannot tell', async () => {
    localStorage.setItem('accessToken', 'test');
    sinon.stub(window, 'fetch').resolves(
      new Response(
        JSON.stringify({
          ...held,
          outcome: 'indeterminate',
          scope: 'saved',
          approval_route: null,
        })
      )
    );
    const el = await fixture<EffectiveAccessPreview>(
      html`<effective-access-preview
        .subject=${{ kind: 'member', id: 'user-1' }}
        .toolId=${'builtin/ask_user'}
      ></effective-access-preview>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('[data-outcome]') !== null);
    const badge = root.querySelector('[data-outcome]')!;
    expect(badge.getAttribute('variant')).to.equal('neutral');
    expect(root.textContent).to.contain('Saved scope');
  });

  it('only loads the preview and shows inheritance in the opted-in frame', async () => {
    localStorage.setItem('accessToken', 'test');
    let choices = 0;
    sinon.stub(window, 'fetch').callsFake(async (url) => {
      const path = String(url);
      if (path.endsWith('/connected-mcp-clients'))
        return new Response(
          JSON.stringify([
            {
              client_id: 'desk',
              client_name: 'Desk client',
              user_id: 'user-1',
              user_name: 'janedoe',
              first_use: null,
              last_use: null,
              tool_calls: 0,
              tool_set_id: null,
              inherited_tool_sets: [
                { source: 'team', label: 'Support', name: 'Payments' },
              ],
            },
          ])
        );
      if (path.endsWith('/effective-access/choices')) {
        choices++;
        return new Response(
          JSON.stringify({
            subjects: [
              {
                kind: 'client',
                id: 'user-1:desk',
                name: 'Desk client',
                detail: '',
              },
            ],
            tools: [],
          })
        );
      }
      return new Response(JSON.stringify([]));
    });
    const el = await fixture<ConnectedMcpClients>(
      html`<connected-mcp-clients></connected-mcp-clients>`
    );
    const root = el.shadowRoot!;
    await waitUntil(() => root.querySelector('table'));
    const expectPreviousFrame = () => {
      expect(root.querySelector('effective-access-preview')).to.equal(null);
      expect(root.textContent).not.to.contain('Inherits');
      expect(root.textContent).not.to.contain('Preview');
    };
    expectPreviousFrame();
    expect(choices).to.equal(0);
    setNewConsoleForTest(true);
    await waitUntil(() => root.querySelector('effective-access-preview'));
    expect(customElements.get('effective-access-preview')).to.equal(
      EffectiveAccessPreview
    );
    expect(root.textContent?.replace(/\s+/g, ' ')).to.contain(
      'Inherits Payments from team Support'
    );
    const preview = root.querySelector('effective-access-preview')!;
    await waitUntil(() =>
      preview.shadowRoot?.querySelector(
        'select[aria-label="Who"] option[value="client|user-1:desk"]'
      )
    );
    const button = [...root.querySelectorAll('sl-button')].find(
      (b) => b.textContent?.trim() === 'Preview'
    )!;
    for (const width of [390, 820, 1280, 1440]) {
      await setViewport({ width, height: 844 });
      expect(el.scrollWidth, String(width)).to.be.at.most(el.clientWidth);
      if (width < 768) {
        const picker = preview.shadowRoot!.querySelector('select')!;
        expect(picker.getBoundingClientRect().height).to.be.at.least(44);
        expect(button.getBoundingClientRect().height).to.be.at.least(44);
      }
    }
    (button as HTMLElement).click();
    await preview.updateComplete;
    expect(
      preview.shadowRoot!.querySelector<HTMLSelectElement>(
        'select[aria-label="Who"]'
      )!.value
    ).to.equal('client|user-1:desk');
    setNewConsoleForTest(false);
    await el.updateComplete;
    expectPreviousFrame();
    expect(choices).to.equal(1);
  });
});
