import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import { invalidateApiCaches } from '../api';
import { resetConfirmDialogForTests } from './confirm-dialog';
import { answerConfirmDialog } from '../utils/test-confirm-dialog';
import './outcome-definition-settings';
import {
  historyLabel,
  type OutcomeDefinitionSettings,
} from './outcome-definition-settings';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const DEFINITION = {
  id: 'def-1',
  name: 'Tickets',
  unit_label: 'tickets resolved',
  project_id: null,
  matcher: { type: 'reported', reported_type: 'ticket_resolved' },
  dedupe_key: 'reference',
  value: { amount: '12.50', currency: 'USD' },
  is_enabled: true,
  backfill: {
    status: 'complete',
    count: 42,
    completed_at: '2026-11-01T00:00:00Z',
    window_days: 30,
  },
  created_at: '2026-11-01T00:00:00Z',
  updated_at: '2026-11-01T00:00:00Z',
};

const LIST = {
  builtin: [
    { kind: 'pull_request', label: 'Pull requests' },
    { kind: 'merge_request', label: 'Merge requests' },
    { kind: 'issue', label: 'Issues' },
    { kind: 'artifact', label: 'Published files' },
  ],
  items: [DEFINITION],
};

function stubApi(permissions: string[], patchStatus = 200) {
  const deletes: string[] = [];
  sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const path = new URL(url, window.location.origin).pathname;
      if (path === '/api/v1/auth/users/me')
        return json({ id: 'u1', permissions });
      if (
        path.startsWith('/api/v1/outcomes/definitions/') &&
        init?.method === 'DELETE'
      ) {
        deletes.push(path);
        return new Response(null, { status: 204 });
      }
      if (init?.method === 'PATCH') {
        return json({ detail: 'Could not save' }, patchStatus);
      }
      if (path === '/api/v1/outcomes/definitions') return json(LIST);
      return json({}, 404);
    });
  return deletes;
}

async function mount(): Promise<OutcomeDefinitionSettings> {
  const el = await fixture<OutcomeDefinitionSettings>(
    html`<outcome-definition-settings></outcome-definition-settings>`
  );
  await waitUntil(
    () => el.shadowRoot!.querySelectorAll('tbody tr').length === 5
  );
  return el;
}

function actionsOf(el: OutcomeDefinitionSettings): any[] {
  const row = el.shadowRoot!.querySelector('tr[data-definition="def-1"]')!;
  return (row.querySelector('resource-actions') as any).actions;
}

describe('outcome-definition-settings', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-token'));
  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
    invalidateApiCaches();
  });

  it('lists the four built-in kinds first, read only, then the definitions', async () => {
    // AC 24. Protects the built-in rows' place and their lack of controls;
    // rejects an edit control on a kind the account cannot change.
    stubApi(['manage_budgets']);
    const el = await mount();
    const rows = Array.from(el.shadowRoot!.querySelectorAll('tbody tr'));
    expect(
      rows.slice(0, 4).map((r) => r.getAttribute('data-builtin'))
    ).to.deep.equal(['pull_request', 'merge_request', 'issue', 'artifact']);
    for (const row of rows.slice(0, 4)) {
      expect(row.textContent).to.contain('Built-in');
      expect(row.querySelector('button, resource-actions, sl-switch')).to.equal(
        null
      );
    }
    expect(rows[4].textContent).to.contain('Reported · ticket_resolved');
    expect(rows[4].textContent).to.contain('30d · 42 counted');
    expect(rows[4].textContent).to.contain('$12.50');
  });

  it('deletes only after the shared confirmation, as a danger outline', async () => {
    // AC 24. Protects the destructive-action rule; rejects a delete that
    // skips confirmDialog or one the operator declined.
    const deletes = stubApi(['manage_budgets']);
    resetConfirmDialogForTests();
    const el = await mount();
    const remove = actionsOf(el).find((a) => a.id === 'delete');
    expect(remove.variant).to.equal('danger');
    expect(remove.outline).to.equal(true);
    remove.onClick();
    const asked = await answerConfirmDialog(false);
    expect(asked).to.contain('Delete Tickets?');
    await el.updateComplete;
    expect(deletes).to.deep.equal([]);
    remove.onClick();
    await answerConfirmDialog(true);
    await waitUntil(() => deletes.length === 1);
    expect(deletes).to.deep.equal(['/api/v1/outcomes/definitions/def-1']);
  });

  it('disables every write control without manage_budgets', async () => {
    // AC 25. Protects the console half of the permission; rejects controls
    // that would only fail with a 403 after a click.
    stubApi(['view_audit_logs']);
    const el = await mount();
    const root = el.shadowRoot!;
    expect(
      (root.querySelector('[data-testid="add-outcome"]') as any).disabled
    ).to.equal(true);
    expect(actionsOf(el).every((a) => a.disabled)).to.equal(true);
    const row = root.querySelector('tr[data-definition="def-1"]')!;
    expect(
      (row.querySelector('.name-button') as HTMLButtonElement).disabled
    ).to.equal(true);
    expect((row.querySelector('sl-switch') as any).disabled).to.equal(true);
  });

  it('names each backfill state the way the spec words it', () => {
    // Protects the History column copy.
    const at = (status: string, count: number | null = null) =>
      historyLabel({
        ...DEFINITION,
        backfill: { ...DEFINITION.backfill, status, count },
      } as any);
    expect(at('complete', 42)).to.equal('30d · 42 counted');
    expect(at('not_available')).to.equal('Not available for argument filters');
    expect(at('pending')).to.equal('Counting…');
    expect(at('failed')).to.equal('Failed');
  });

  it('puts the switch back when the change is refused', async () => {
    // Protects the enabled column from showing a state the server refused
    // (rejects a switch left "off" while counting continues).
    stubApi(['manage_budgets'], 500);
    const el = await mount();
    const toggle = el.shadowRoot!.querySelector<any>(
      'tr[data-definition="def-1"] sl-switch'
    )!;
    toggle.checked = false;
    toggle.dispatchEvent(new Event('sl-change'));
    await waitUntil(() => toggle.checked === true, 'switch reverted');
  });
});
