import { expect, fixture, html, nextFrame, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';

import './api-keys-view.ts';
import type { ApiKeysView } from './api-keys-view';
import { unifiedWebSocketManager } from '../../../services/unified-websocket-manager';
import { resetConfirmDialogForTests } from '../../../components/confirm-dialog';
import { bulkActionButton, bulkCountText } from '../../../utils/test-bulk-bar';

function stubKeyRequests(): sinon.SinonStub {
  const request = sinon.stub(window, 'fetch');
  request
    .withArgs('/api/v1/tool-sets')
    .callsFake(async () => new Response('[]'));
  return request;
}

describe('ApiKeysView', () => {
  let fetchStub: sinon.SinonStub;
  let wsStub: sinon.SinonStub;

  beforeEach(() => {
    wsStub = sinon.stub(unifiedWebSocketManager, 'send').returns(true);
    localStorage.setItem('accessToken', 'test-access-token');
    localStorage.setItem('refreshToken', 'test-refresh-token');

    fetchStub = stubKeyRequests();
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();

        if (
          url.includes('/api/v1/auth/api-keys') &&
          !url.includes('/governance') &&
          (!init || !init.method || init.method === 'GET')
        ) {
          // The server searches by name now (#1694).
          if (new URL(url, window.location.origin).searchParams.get('q')) {
            return new Response('[]', {
              status: 200,
              headers: {
                'Content-Type': 'application/json',
                'X-Total-Count': '0',
                'X-Retired-Count': '0',
              },
            });
          }
          return new Response(
            JSON.stringify([
              {
                id: 'key-1',
                name: 'OpenClaw Managed Key',
                created_at: '2026-03-10T09:00:00Z',
                last_used_at: '2026-03-10T09:45:00Z',
                last_activity_at: '2026-03-10T10:00:00Z',
                activity_status: 'recently_active',
                expires_at: null,
                recent_model_calls: 2,
                recent_tool_calls: 1,
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.includes('/api/v1/auth/api-keys/key-1/governance')) {
          return new Response(
            JSON.stringify({
              subject_type: 'api_keys',
              subject_id: 'key-1',
              config: {
                allowed_models: ['openai/gpt-5'],
                model_budgets: {
                  'openai/gpt-5': { monthly_usd_limit: 10 },
                },
                tool_rules: {
                  search_issues: [{ action: 'require_approval' }],
                },
              },
            }),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.endsWith('/api/v1/tools')) {
          return new Response(
            JSON.stringify([
              {
                name: 'search_issues',
                description: 'Search GitHub issues',
                schema: { properties: { query: { type: 'string' } } },
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.endsWith('/api/v1/approval-routes?include_generated=false')) {
          return new Response(
            JSON.stringify([
              {
                id: 'wf-1',
                name: 'Default Approval',
                approval_type: 'standard',
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }

        if (url.endsWith('/api/v1/features')) {
          return new Response(JSON.stringify({ features: {} }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }

        return new Response(
          JSON.stringify({ detail: `Unhandled request: ${url}` }),
          { status: 500, headers: { 'Content-Type': 'application/json' } }
        );
      }
    );
  });

  afterEach(() => {
    wsStub.restore();
    fetchStub.restore();
    localStorage.clear();
  });

  it('shows the reason the API refused key deletion', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    const reason = 'The key is still referenced and could not be deleted.';
    fetchStub
      .withArgs(
        '/api/v1/auth/api-keys/key-1',
        sinon.match({ method: 'DELETE' })
      )
      .resolves(
        new Response(JSON.stringify({ detail: reason }), { status: 409 })
      );
    const action = element.shadowRoot!.querySelector(
      'resource-actions'
    ) as HTMLElement & {
      actions: { onClick: () => void }[];
    };
    action.actions[0].onClick();
    await waitUntil(() =>
      document
        .querySelector('confirm-dialog')
        ?.shadowRoot?.querySelector('sl-dialog[open]')
    );
    (
      document
        .querySelector('confirm-dialog')!
        .shadowRoot!.querySelector(
          '[data-testid="confirm-dialog-confirm"]'
        ) as HTMLElement
    ).click();
    await waitUntil(() =>
      [...document.querySelectorAll('sl-alert')].some((alert) =>
        alert.textContent?.includes(reason)
      )
    );
    resetConfirmDialogForTests();
  });

  it('pages keys at 25 by default (#1585)', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    expect(element.table.pageSize).to.equal(25);
  });

  it('asks the server for one page of live keys, not every key (#1694)', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    const listCalls = fetchStub
      .getCalls()
      .map((call) => String(call.args[0]))
      .filter((url) => /\/auth\/api-keys(\?|$)/.test(url));
    expect(listCalls.length).to.be.greaterThan(0);
    const params = new URL(listCalls[0], window.location.origin).searchParams;
    expect(params.get('limit')).to.equal('25');
    expect(params.get('offset')).to.equal('0');
    expect(params.get('include_retired')).to.equal('false');
    expect(params.get('sort')).to.equal('-created');
  });

  it('pages through the server total and fetches the next page', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (/\/auth\/api-keys\?/.test(url)) {
        const offset = Number(
          new URL(url, window.location.origin).searchParams.get('offset')
        );
        const rows = Array.from({ length: offset === 0 ? 25 : 5 }, (_, i) => ({
          id: `key-${offset + i}`,
          name: `Key ${offset + i}`,
          created_at: '2026-03-10T09:00:00Z',
          last_used_at: null,
          activity_status: 'idle',
          expires_at: null,
        }));
        return new Response(JSON.stringify(rows), {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'X-Total-Count': '30',
            'X-Retired-Count': '0',
          },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    expect(element.table.totalRows).to.equal(30);
    expect(element.table.canNextPage).to.equal(true);
    element.table.setPageIndex(1);
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('offset=25'))
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('Key 29');
  });

  it('steps back a page when the last key on a later page is gone', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    // 25 keys remain after the only key on page 2 was revoked.
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (/\/auth\/api-keys\?/.test(url)) {
        const offset = Number(
          new URL(url, window.location.origin).searchParams.get('offset')
        );
        const rows =
          offset === 0
            ? Array.from({ length: 25 }, (_, i) => ({
                id: `key-${i}`,
                name: `Key ${i}`,
                created_at: '2026-03-10T09:00:00Z',
                last_used_at: null,
                activity_status: 'idle',
                expires_at: null,
              }))
            : [];
        return new Response(JSON.stringify(rows), {
          status: 200,
          headers: {
            'Content-Type': 'application/json',
            'X-Total-Count': '25',
            'X-Retired-Count': '0',
          },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    element.table.setPageIndex(1);
    await waitUntil(() => element.table.pageIndex === 0, 'clamped to page 1');
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    expect(element.shadowRoot?.textContent).to.contain('Key 24');
  });

  it('loads keys without fetching catalogs, including when creating a key', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    const urls = () => fetchStub.getCalls().map((call) => String(call.args[0]));
    expect(
      urls().some((url) => /tools|approval-routes|features/.test(url))
    ).to.equal(false);
    const createButton = element.shadowRoot!.querySelector(
      'view-header sl-button'
    ) as HTMLElement;
    createButton.click();
    await element.updateComplete;
    expect((element as any).isCreateModalOpen).to.equal(true);
    expect(
      urls().some((url) => /tools|approval-routes|features/.test(url))
    ).to.equal(false);
  });

  it('loads full tool schemas only when the legacy governance entry opens', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    await (element as any).openGovernanceDialog({ id: 'key-1', name: 'Key' });
    expect((element as any).toolCatalog[0].schema).to.deep.equal({
      properties: { query: { type: 'string' } },
    });
    expect((element as any).approvalWorkflows[0].id).to.equal('wf-1');
    expect((element as any).governanceAllowedModels).to.equal('openai/gpt-5');
    const toolCalls = fetchStub
      .getCalls()
      .filter((call) => String(call.args[0]).includes('/api/v1/tools'));
    expect(toolCalls.length).to.equal(1);
    expect(String(toolCalls[0].args[0])).to.equal('/api/v1/tools');
  });

  it('creates an MCP key from the client setup link', async () => {
    const previousUrl = window.location.href;
    window.history.replaceState(null, '', '?purpose=mcp_client');
    try {
      const element = await fixture<ApiKeysView>(
        html`<api-keys-view></api-keys-view>`
      );
      await waitUntil(() => !(element as any).isLoading);
      (element as any).newKeyName = 'Editor';
      await element.handleCreateApiKey();
      const post = fetchStub
        .getCalls()
        .find((call) => call.args[1]?.method === 'POST');
      expect(JSON.parse(String(post?.args[1]?.body)).purpose).to.equal(
        'mcp_client'
      );
    } finally {
      window.history.replaceState(null, '', previousUrl);
    }
  });

  it('renders activity status', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );

    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;

    let content = element.shadowRoot?.textContent || '';
    expect(content).to.contain('OpenClaw Managed Key');
    expect(content).to.contain('Recently active');
    expect(content).to.contain('2 model');
    expect(content).to.contain('1 tool');
  });

  it('shows created and last activity as ages with the date in title', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;
    await nextFrame();

    const content = element.shadowRoot?.textContent || '';
    expect(content).not.to.contain(
      new Date('2026-03-10T09:00:00Z').toLocaleDateString()
    );
    const titled = Array.from(
      element.shadowRoot?.querySelectorAll('span[title]') ?? []
    ).filter((span) => /ago$/.test(span.textContent?.trim() ?? ''));
    expect(titled.length).to.be.greaterThan(0);
    expect(titled[0].getAttribute('title')).to.contain('2026');
  });

  it('keeps recently active chips primary so they do not look idle', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (
        url.includes('/api/v1/auth/api-keys') &&
        !url.includes('/governance')
      ) {
        return new Response(
          JSON.stringify([
            {
              id: 'recent-key',
              name: 'Recent Key',
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: '2026-03-10T09:45:00Z',
              activity_status: 'recently_active',
              expires_at: null,
            },
            {
              id: 'live-key',
              name: 'Live Key',
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: '2026-03-10T10:00:00Z',
              activity_status: 'active_now',
              expires_at: null,
            },
            {
              id: 'idle-key',
              name: 'Idle Key',
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: null,
              activity_status: 'idle',
              expires_at: null,
            },
            {
              id: 'revoked-key',
              name: 'Revoked Key',
              created_at: '2026-03-01T09:00:00Z',
              last_used_at: null,
              activity_status: 'revoked',
              expires_at: null,
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );

    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    (element as any).showAllKeys = true;
    await element.updateComplete;

    const chipVariants = Object.fromEntries(
      Array.from(
        element.shadowRoot?.querySelectorAll('sl-badge.chip') || []
      ).map((badge) => [
        badge.textContent?.trim(),
        badge.getAttribute('variant'),
      ])
    );
    expect(chipVariants).to.deep.equal({
      'Recently active': 'success',
      'Active now': 'success',
      Idle: 'neutral',
      Revoked: 'danger',
    });
  });

  it('hides revoked and expired keys behind a footer and reveals them on Show all', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (
        url.includes('/api/v1/auth/api-keys') &&
        !url.includes('/governance')
      ) {
        return new Response(
          JSON.stringify([
            {
              id: 'live-key',
              name: 'Production Key',
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: null,
              activity_status: 'idle',
              expires_at: null,
            },
            {
              id: 'revoked-key',
              name: 'Flow Execution 389da654',
              created_at: '2026-03-01T09:00:00Z',
              last_used_at: null,
              activity_status: 'revoked',
              expires_at: null,
            },
            {
              id: 'expired-key',
              name: 'Old Laptop Key',
              created_at: '2025-03-01T09:00:00Z',
              last_used_at: null,
              activity_status: 'idle',
              expires_at: '2025-06-01T09:00:00Z',
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );

    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;

    let content = element.shadowRoot?.textContent || '';
    expect(content).to.contain('Production Key');
    expect(content).to.not.contain('Flow Execution 389da654');
    expect(content).to.not.contain('Old Laptop Key');
    expect(content).to.contain('2 keys are revoked or expired and hidden');

    const showAll = Array.from(
      element.shadowRoot?.querySelectorAll('.link-button') || []
    ).find((button) => button.textContent?.trim() === 'Show all');
    expect(showAll, 'Show all control is rendered').to.exist;

    (showAll as HTMLButtonElement).click();
    // Show all asks the server for the retired keys (#1694).
    await waitUntil(
      () =>
        fetchStub
          .getCalls()
          .some((call) =>
            String(call.args[0]).includes('include_retired=true')
          ),
      'Show all did not refetch with retired keys'
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;

    content = element.shadowRoot?.textContent || '';
    expect(content).to.contain('Flow Execution 389da654');
    expect(content).to.contain('Old Laptop Key');
    expect(content).to.contain('Revoked');
    expect(content).to.contain('Expired');
  });

  it('offers Revoke only on keys that can still be used', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (
        url.includes('/api/v1/auth/api-keys') &&
        !url.includes('/governance')
      ) {
        return new Response(
          JSON.stringify([
            {
              id: 'live-key',
              name: 'Production Key',
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: null,
              activity_status: 'idle',
              expires_at: null,
            },
            {
              id: 'revoked-key',
              name: 'Flow Execution 389da654',
              created_at: '2026-03-01T09:00:00Z',
              last_used_at: null,
              activity_status: 'revoked',
              expires_at: null,
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );

    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    (element as any).showAllKeys = true;
    await element.updateComplete;

    // No standalone danger button survives: the action lives in a kebab.
    expect(element.shadowRoot?.querySelector('sl-button[variant="danger"]')).to
      .not.exist;

    const actionLists = Array.from(
      element.shadowRoot?.querySelectorAll('resource-actions') || []
    ).map((element_) => (element_ as any).actions as { id: string }[]);
    expect(actionLists.length).to.equal(2);
    expect(actionLists[0].map((action) => action.id)).to.deep.equal(['revoke']);
    expect(actionLists[1].map((action) => action.id)).to.deep.equal(['delete']);
  });

  it('revokes every selected key from the bulk bar after listing them', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    fetchStub.callsFake(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = typeof input === 'string' ? input : input.toString();
        if (
          url.includes('/api/v1/auth/api-keys') &&
          !url.includes('/governance') &&
          (!init || !init.method || init.method === 'GET')
        ) {
          return new Response(
            JSON.stringify([
              {
                id: 'key-a',
                name: 'Build Key',
                created_at: '2026-03-10T09:00:00Z',
                last_used_at: null,
                activity_status: 'idle',
                expires_at: null,
              },
              {
                id: 'key-b',
                name: 'Deploy Key',
                created_at: '2026-03-10T09:00:00Z',
                last_used_at: null,
                activity_status: 'idle',
                expires_at: null,
              },
              {
                id: 'key-c',
                name: 'Laptop Key',
                created_at: '2026-03-10T09:00:00Z',
                last_used_at: null,
                activity_status: 'idle',
                expires_at: null,
              },
            ]),
            { status: 200, headers: { 'Content-Type': 'application/json' } }
          );
        }
        if (url.endsWith('/api/v1/features')) {
          return new Response(JSON.stringify({ features: {} }), {
            status: 200,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        return new Response('{}', {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
    );

    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;

    // Nothing selected: the bar is docked in the toolbar from the first
    // paint, so ticking a box costs the table no height.
    expect(element.shadowRoot!.querySelector('list-bulk-bar')).to.not.equal(
      null
    );

    // Pick the first row, then shift-extend to the third.
    element.selection.toggle('key-a');
    element.selection.toggle('key-c', true);
    await element.updateComplete;
    const bar = element.shadowRoot!.querySelector('list-bulk-bar')!;
    expect(Array.from(element.selection.selectedIds)).to.deep.equal([
      'key-a',
      'key-b',
      'key-c',
    ]);
    expect(bulkCountText(bar)).to.contain('3 selected');
    expect(
      element
        .shadowRoot!.querySelector('tr[data-selection-id="key-b"]')!
        .getAttribute('aria-selected')
    ).to.equal('true');

    const revokeButton = (await bulkActionButton(bar, 'revoke'))!;
    revokeButton.click();

    await waitUntil(
      () => !!document.querySelector('confirm-dialog'),
      'no confirm dialog'
    );
    const dialog = document.querySelector('confirm-dialog')!;
    await (dialog as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const dialogText = dialog.shadowRoot!.textContent!.replace(/\s+/g, ' ');
    expect(dialogText).to.contain('Revoke 3 keys?');
    expect(dialogText).to.contain('Build Key, Deploy Key, Laptop Key');

    const deletes = () =>
      fetchStub
        .getCalls()
        .filter((call) => (call.args[1] as RequestInit)?.method === 'DELETE');
    expect(deletes().length, 'revoked before confirming').to.equal(0);

    const confirmButton = dialog.shadowRoot!.querySelector<HTMLElement>(
      '[data-testid="confirm-dialog-confirm"]'
    )!;
    await (confirmButton as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    confirmButton.click();

    await waitUntil(() => deletes().length === 3, 'not every key was revoked');
    expect(
      deletes()
        .map((call) => String(call.args[0]))
        .sort()
    ).to.deep.equal([
      '/api/v1/auth/api-keys/key-a',
      '/api/v1/auth/api-keys/key-b',
      '/api/v1/auth/api-keys/key-c',
    ]);
    resetConfirmDialogForTests();
  });

  it('docks the bulk bar in the shared toolbar without moving the rows', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;

    const toolbar = element.shadowRoot!.querySelector('list-toolbar');
    expect(toolbar, 'the shared list toolbar').to.not.equal(null);
    const bar = toolbar!.querySelector('list-bulk-bar[slot="bulk"]');
    expect(bar, 'bulk bar in the toolbar slot').to.not.equal(null);

    const bodyTop = () =>
      element.shadowRoot!.querySelector('tbody')!.getBoundingClientRect().top;
    const before = bodyTop();

    element.selection.toggle('key-1');
    await element.updateComplete;
    await nextFrame();
    expect(bulkCountText(bar!)).to.contain('1 selected');
    expect(toolbar!.hasAttribute('selecting')).to.equal(true);
    expect(bodyTop(), 'selecting pushed the key rows down').to.equal(before);

    element.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'Escape', bubbles: true })
    );
    await element.updateComplete;
    await nextFrame();
    expect(element.selection.count).to.equal(0);
    expect(toolbar!.hasAttribute('selecting')).to.equal(false);
    expect(bodyTop(), 'clearing moved the key rows').to.equal(before);
  });

  it('searches and sorts through the shared table', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;
    const table = element.shadowRoot!.querySelector('data-table')!;
    expect(table.querySelector('table')!.getAttribute('aria-label')).to.equal(
      'API keys'
    );
    expect(
      table.querySelector('th[aria-sort] .sort-button[data-sort-key="name"]'),
      'Name sorts'
    ).to.not.equal(null);

    element.table.setSearch('no such key');
    // The search runs on the server: wait for the searched page.
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('q=no+such+key'))
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    await (table as unknown as { updateComplete: Promise<unknown> })
      .updateComplete;
    const state = table.querySelector('table-state');
    expect(state?.getAttribute('kind')).to.equal('no-results');
    expect(new URLSearchParams(window.location.search).get('q')).to.equal(
      'no such key'
    );
    element.table.clearFilters();
    window.history.replaceState(null, '', window.location.pathname);
  });

  it('searches flow keys by the name the list shows', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    element.table.setSearch('Flow run 9910dacd');
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) =>
          String(call.args[0]).includes('q=Flow+Execution+9910dacd')
        )
    );
    await waitUntil(() => !(element as any).isLoading);
    element.table.clearFilters();
    window.history.replaceState(null, '', window.location.pathname);
  });

  it('keeps a user-chosen Flow run name unchanged when searching', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    element.table.setSearch('Flow run helper');
    await waitUntil(() =>
      fetchStub
        .getCalls()
        .some((call) => String(call.args[0]).includes('q=Flow+run+helper'))
    );
    await waitUntil(() => !(element as any).isLoading);
    element.table.clearFilters();
    window.history.replaceState(null, '', window.location.pathname);
  });

  it('renders Agent badge when managed_agent_id is present', async () => {
    fetchStub.restore();
    fetchStub = stubKeyRequests();
    fetchStub.callsFake(async (input: RequestInfo | URL) => {
      const url = typeof input === 'string' ? input : input.toString();
      if (
        url.includes('/api/v1/auth/api-keys') &&
        !url.includes('/governance')
      ) {
        return new Response(
          JSON.stringify([
            {
              id: 'managed-key-1',
              name: 'OpenClaw Managed Key',
              managed_agent_id: 'agent-123',
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: '2026-03-10T09:45:00Z',
              activity_status: 'recently_active',
              expires_at: null,
            },
            {
              id: 'user-key-1',
              name: 'Personal Dev Key',
              managed_agent_id: null,
              created_at: '2026-03-10T09:00:00Z',
              last_used_at: null,
              activity_status: 'idle',
              expires_at: null,
            },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        );
      }
      if (url.endsWith('/api/v1/features')) {
        return new Response(JSON.stringify({ features: {} }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response('{}', {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });

    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );

    await waitUntil(
      () => !(element as any).isLoading,
      'API keys view did not finish loading'
    );
    await element.updateComplete;

    const badges = Array.from(
      element.shadowRoot?.querySelectorAll('sl-badge') || []
    );
    const badgeTexts = badges.map((b) => b.textContent?.trim());
    expect(badgeTexts).to.include('Agent');
  });

  describe('one-time key dialog', () => {
    const openKeyDialog = async () => {
      const element = await fixture<ApiKeysView>(
        html`<api-keys-view></api-keys-view>`
      );
      await waitUntil(() => !(element as any).isLoading);
      (element as any).newlyCreatedKey = {
        id: 'key-new',
        name: 'CI key',
        key: 'pl_example_secret_value',
        created_at: '2026-03-10T09:00:00Z',
      };
      (element as any).isShowKeyModalOpen = true;
      await element.updateComplete;
      const dialog = element.shadowRoot!.querySelector(
        'sl-dialog[label="API key created"]'
      ) as HTMLElement;
      return { element, dialog };
    };

    const requestClose = (dialog: HTMLElement, source: string) => {
      const event = new CustomEvent('sl-request-close', {
        cancelable: true,
        detail: { source },
      });
      dialog.dispatchEvent(event);
      return event.defaultPrevented;
    };

    afterEach(() => {
      sinon.restore();
      delete (navigator as any).clipboard;
    });

    it('stays open on Esc and overlay clicks until the user confirms', async () => {
      const { element, dialog } = await openKeyDialog();
      expect(requestClose(dialog, 'keyboard')).to.equal(true);
      expect(requestClose(dialog, 'overlay')).to.equal(true);
      expect(requestClose(dialog, 'close-button')).to.equal(false);
      const done = dialog.querySelector(
        'sl-button[slot="footer"]'
      ) as HTMLElement;
      expect(done.textContent?.trim()).to.equal('I have copied my key');
      done.click();
      await element.updateComplete;
      expect((element as any).isShowKeyModalOpen).to.equal(false);
    });

    it('shows the key in a read-only field with a usage hint', async () => {
      const { dialog } = await openKeyDialog();
      const input = dialog.querySelector('sl-input.key-field') as any;
      expect(input).to.exist;
      expect(input.readonly).to.equal(true);
      expect(input.value).to.equal('pl_example_secret_value');
      expect(input.getAttribute('label')).to.equal('API key');
      expect(dialog.querySelector('.usage-hint')?.textContent).to.include(
        'Authorization: Bearer'
      );
    });

    it('copies with a labelled button and announces success', async () => {
      const writeText = sinon.stub().resolves();
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: { writeText },
      });
      const { element, dialog } = await openKeyDialog();
      const button = dialog.querySelector('sl-button.copy-key') as HTMLElement;
      expect(button.textContent?.trim()).to.equal('Copy key');
      button.click();
      await waitUntil(() => (element as any).keyCopyStatus === 'copied');
      await element.updateComplete;
      expect(writeText.calledOnceWith('pl_example_secret_value')).to.equal(
        true
      );
      expect(button.textContent?.trim()).to.equal('Copied');
      expect(dialog.querySelector('[role="status"]')?.textContent).to.include(
        'API key copied'
      );
    });

    it('falls back to selecting the key when the clipboard API is missing', async () => {
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true,
        value: undefined,
      });
      sinon.stub(document, 'execCommand').returns(false);
      const { element, dialog } = await openKeyDialog();
      expect(dialog.textContent).to.include('press Ctrl+C (Cmd+C on Mac)');
      const input = dialog.querySelector('sl-input.key-field') as any;
      const select = sinon.spy(input, 'select');
      (dialog.querySelector('sl-button.copy-key') as HTMLElement).click();
      await waitUntil(() => (element as any).keyCopyStatus === 'manual');
      await element.updateComplete;
      expect(select.called).to.equal(true);
      expect(dialog.querySelector('[role="status"]')?.textContent).to.include(
        'press Ctrl+C'
      );

      input.dispatchEvent(new Event('sl-focus'));
      expect(select.callCount).to.be.greaterThan(1);
    });
  });

  it('lets the keys table scroll sideways on a narrow screen', async () => {
    const element = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    await waitUntil(() => !(element as any).isLoading);
    await element.updateComplete;
    const table = element.shadowRoot!.querySelector('table.styled-table')!;
    const scroller = table.parentElement!;
    expect(scroller.classList.contains('table-scroll')).to.equal(true);
    expect(getComputedStyle(scroller).overflowX).to.equal('auto');
  });
  it('points operators to agent pages for agent credentials', async () => {
    const el = await fixture<ApiKeysView>(
      html`<api-keys-view></api-keys-view>`
    );
    const hint = el.shadowRoot!.querySelector('[data-agent-keys-hint]')!;
    expect(hint.textContent).to.contain(
      "Create new agent keys in each agent's Credentials tab."
    );
    expect(hint.querySelector('a')!.getAttribute('href')).to.equal(
      '/console/agents'
    );
  });
});
