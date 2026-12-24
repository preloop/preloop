import { Router } from '../../router';
/**
 * Repro suite for the Policies page bug hunt (2026-09-04). The header opens the shared editor.
 * Dialog regressions exercise the form still used for policy edits.
 */
import { html, fixture, expect, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import '../../components/view-header.ts';
import './policies-view';
import type { PoliciesView } from './policies-view';
import '../../components/policy-generate-dialog';
import type { PolicyGenerateDialog } from '../../components/policy-generate-dialog';

function json(data: unknown, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

interface StubOpts {
  tools?: unknown[];
  workflows?: unknown[];
  modelIORules?: unknown[];
  createStatus?: number;
  calls: Array<{ url: string; method: string; body: any }>;
}

function stubFetch(opts: StubOpts) {
  return sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const method = (init?.method || 'GET').toUpperCase();
      let body: any = null;
      if (typeof init?.body === 'string') {
        try {
          body = JSON.parse(init.body);
        } catch {
          body = init.body;
        }
      }
      opts.calls.push({ url, method, body });
      if (url.endsWith('/auth/users/me')) return json({ permissions: null });

      if (url.endsWith('/api/v1/tools/rules') && method === 'GET') {
        return json(opts.tools ?? []);
      }
      if (
        url.endsWith('/api/v1/approval-routes?include_generated=false') &&
        method === 'GET'
      ) {
        return json(opts.workflows ?? []);
      }
      if (url.includes('/api/v1/features')) {
        return json({ plugins: [], features: {} });
      }
      if (url.includes('/api/v1/policies/model-io-rules') && method === 'GET') {
        return json({ rules: opts.modelIORules ?? [] });
      }
      if (
        url.endsWith('/api/v1/policies/model-io-rules') &&
        method === 'POST'
      ) {
        if (opts.createStatus && opts.createStatus >= 400) {
          return json({ detail: 'Permission denied' }, opts.createStatus);
        }
        return json(body);
      }
      if (url.endsWith('/api/v1/tool-configurations') && method === 'POST') {
        return json({ id: 'cfg-new', ...body });
      }
      if (url.includes('/access-rules') && method === 'POST') {
        return json({ id: 'rule-new', ...body }, 201);
      }
      if (url.includes('/api/v1/access-rules/') && method === 'PUT') {
        return json({ id: url.split('/').pop(), ...body });
      }
      if (url.includes('/api/v1/access-rules/') && method === 'DELETE') {
        return new Response(null, { status: 204 });
      }
      if (url.includes('/api/v1/policies/export')) {
        return new Response('version: "1.0"\n', { status: 200 });
      }
      if (url.includes('/api/v1/policies/versions')) {
        // PolicyVersionListResponse, the shape the endpoint really sends.
        return json({ versions: [], total: 0 });
      }
      if (url.includes('/api/v1/policies/generate') && method === 'POST') {
        return json({ yaml: 'version: "1.0"\ntools: []\n', warnings: [] });
      }
      if (url.endsWith('/api/v1/policies/diff') && method === 'POST') {
        return json({
          summary: '1 change',
          has_changes: true,
          changes: { added: [], removed: [], modified: [] },
        });
      }
      return json({ detail: `Unhandled: ${method} ${url}` }, 500);
    });
}

const toolWithDenyRule = {
  name: 'shell',
  description: 'Run a command',
  source: 'builtin',
  source_id: null,
  source_name: 'Built-in',
  schema: {},
  is_enabled: true,
  approval_workflow_id: null,
  has_approval_condition: false,
  config_id: 'cfg-1',
  access_rules: [
    {
      id: 'ar-1',
      action: 'deny',
      condition_expression: 'args.command.contains("rm")',
      condition_type: 'cel',
      priority: 0,
      description: null,
      is_enabled: true,
      approval_workflow_id: null,
    },
  ],
};

function headerButton(element: PoliciesView, label: string) {
  const buttons = Array.from(
    element.shadowRoot!.querySelectorAll('view-header sl-button')
  );
  return buttons.find((b) => b.textContent?.includes(label)) as HTMLElement;
}

async function mount(opts: Partial<StubOpts> = {}) {
  const calls: StubOpts['calls'] = [];
  const stub = stubFetch({ ...opts, calls });
  const element = (await fixture(
    html`<policies-view></policies-view>`
  )) as PoliciesView;
  await waitUntil(() => !(element as any)._loading, 'still loading');
  await element.updateComplete;
  return { element, calls, stub };
}

describe('Rules page repro', () => {
  let stub: sinon.SinonStub | undefined;

  beforeEach(() => {
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');
  });

  afterEach(() => {
    stub?.restore();
    (window.fetch as any).restore?.();
    localStorage.clear();
  });

  it('R1 header Add rule starts the shared editor at scope', async () => {
    const m = await mount();
    stub = m.stub;
    const go = sinon.stub(Router, 'go').returns(false);
    try {
      headerButton(m.element, 'Add rule').click();
      await waitUntil(() => go.called);
      const url = new URL(String(go.firstCall.args[0]), location.origin);
      expect(url.pathname).to.equal('/console/rule-editor');
      expect(url.searchParams.get('step')).to.equal('scope');
      expect(url.searchParams.has('tool')).to.equal(false);
    } finally {
      go.restore();
    }
  });

  it('R5 a saved tool access rule is shown as deny with its condition', async () => {
    const m = await mount({ tools: [toolWithDenyRule] });
    stub = m.stub;
    const card = m.element.shadowRoot!.querySelector(
      '[data-rule-id="shell"]'
    ) as HTMLElement;
    expect(card).to.exist;
    const badge = card.querySelector('sl-badge') as HTMLElement;
    expect(badge.textContent?.trim()).to.equal('Deny');
    expect(card.querySelector('code')?.textContent).to.contain(
      'contains("rm")'
    );
  });

  it('R6 clicking a tool rule opens it for edit with card actions', async () => {
    const m = await mount({ tools: [toolWithDenyRule] });
    stub = m.stub;
    const card = m.element.shadowRoot!.querySelector(
      '[data-rule-id="shell"] .access-rule-header'
    ) as HTMLElement;
    const go = sinon.stub(Router, 'go').returns(false);
    try {
      card.click();
      await waitUntil(() => go.called);
      const params = new URL(String(go.firstCall.args[0]), location.origin)
        .searchParams;
      expect(params.get('tool')).to.equal('shell');
      expect(params.get('rule')).to.equal('ar-1');
    } finally {
      go.restore();
    }
    const cardEl = m.element.shadowRoot!.querySelector(
      '[data-rule-id="shell"]'
    ) as HTMLElement;
    // B-P2: the card's Enable/Disable and Delete now live in one row menu.
    expect(cardEl.querySelectorAll('sl-dropdown')).to.have.length(1);
    expect(cardEl.querySelectorAll('sl-menu-item')).to.have.length(3);
  });

  it('R9 header Describe a change opens the generate dialog', async () => {
    const m = await mount();
    stub = m.stub;
    headerButton(m.element, 'Describe a change').click();
    await waitUntil(
      () => (m.element as any)._showGenerateDialog === true,
      'generate dialog never opened'
    );
    await m.element.updateComplete;
    const gen = m.element.shadowRoot!.querySelector(
      'policy-generate-dialog'
    ) as PolicyGenerateDialog;
    expect(gen.open).to.be.true;
  });

  it('R10 collapsing Full generated YAML keeps the generate dialog and yaml', async () => {
    const calls: StubOpts['calls'] = [];
    stub = stubFetch({ calls });
    const gen = (await fixture(
      html`<policy-generate-dialog
        open
        currentYaml=""
      ></policy-generate-dialog>`
    )) as PolicyGenerateDialog;
    (gen as any)._prompt = 'deny everything';
    await gen.updateComplete;
    const generate = Array.from(
      gen.shadowRoot!.querySelectorAll('sl-button')
    ).find((b) => b.textContent?.includes('Suggest a rule')) as HTMLElement;
    generate.click();
    await waitUntil(() => Boolean((gen as any)._generatedYaml), 'no yaml');
    await gen.updateComplete;

    const details = gen.shadowRoot!.querySelector('sl-details') as any;
    expect(details).to.exist;
    await details.show();
    await details.hide();
    await gen.updateComplete;

    expect(gen.open, 'inner sl-details must not close the dialog').to.be.true;
    expect((gen as any)._generatedYaml).to.contain('version:');
  });
});
