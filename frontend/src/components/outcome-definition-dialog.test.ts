import { expect, fixture, html, waitUntil } from '@open-wc/testing';
import sinon from 'sinon';
import './outcome-definition-dialog';
import {
  ARGUMENT_COUNT_NOTE,
  HISTORY_NOTE,
  type OutcomeDefinitionDialog,
} from './outcome-definition-dialog';
import type { OutcomeDefinition } from '../outcomes-api';

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

const DRAFT = {
  name: 'Send email',
  unit_label: 'send_email calls',
  matcher: {
    type: 'tool_call',
    server_name: 'mail',
    tool_name: 'send_email',
    argument_filters: {},
  },
  dedupe_key: 'call',
  candidate_arguments: { template: 'invoice', urgent: true },
};

function stored(overrides: Partial<OutcomeDefinition> = {}): OutcomeDefinition {
  return {
    id: 'def-1',
    name: 'Invoices sent',
    unit_label: 'invoices sent',
    project_id: null,
    matcher: {
      type: 'tool_call',
      server_name: 'mail',
      tool_name: 'send_email',
      argument_filters: { template: 'invoice' },
    },
    dedupe_key: 'call',
    value: null,
    is_enabled: true,
    backfill: {
      status: 'not_available',
      count: null,
      completed_at: null,
      window_days: 30,
    },
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
    ...overrides,
  };
}

function stubApi() {
  const writes: { method: string; path: string; body: any }[] = [];
  sinon
    .stub(window, 'fetch')
    .callsFake(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = typeof input === 'string' ? input : input.toString();
      const path = new URL(url, window.location.origin).pathname;
      if (path.endsWith('/outcomes/definitions/draft')) return json(DRAFT);
      if (path.startsWith('/api/v1/outcomes/definitions') && init?.method) {
        const body = JSON.parse(String(init.body));
        writes.push({ method: init.method, path, body });
        return json(stored({ ...body, id: 'def-1' }), 201);
      }
      if (path.startsWith('/api/v1/projects')) return json([]);
      if (path.startsWith('/api/v1/flows')) return json([]);
      return json({}, 404);
    });
  return writes;
}

function field(el: OutcomeDefinitionDialog, name: string): any {
  return el.shadowRoot!.querySelector(`[name="${name}"]`);
}

describe('outcome-definition-dialog', () => {
  beforeEach(() => localStorage.setItem('accessToken', 'test-token'));
  afterEach(() => {
    localStorage.removeItem('accessToken');
    sinon.restore();
  });

  it('prefills from the draft and warns that filtered history is not counted', async () => {
    // Protects the feed hand-off and the spec's history line; rejects a
    // filter saved without the operator learning past calls do not count.
    const writes = stubApi();
    const el = await fixture<OutcomeDefinitionDialog>(
      html`<outcome-definition-dialog
        auditEventId="audit-1"
        open
      ></outcome-definition-dialog>`
    );
    await waitUntil(() => field(el, 'tool')?.value === 'send_email');
    expect(field(el, 'matcher-type').disabled).to.equal(true);
    expect(
      el.shadowRoot!.querySelector('[data-testid="history-note"]')
    ).to.equal(null);
    const box = el.shadowRoot!.querySelector<any>(
      'sl-checkbox[data-name="template"]'
    )!;
    box.checked = true;
    box.dispatchEvent(new Event('sl-change'));
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="history-note"]')!
        .textContent!.trim()
    ).to.equal(HISTORY_NOTE);

    const saved = new Promise<CustomEvent>((resolve) =>
      el.addEventListener('outcome-definition-saved', (e) =>
        resolve(e as CustomEvent)
      )
    );
    await (el as any).save();
    const event = await saved;
    expect(writes).to.have.length(1);
    expect(writes[0].method).to.equal('POST');
    expect(writes[0].body.matcher).to.deep.equal({
      type: 'tool_call',
      server_name: 'mail',
      tool_name: 'send_email',
      argument_filters: { template: 'invoice' },
    });
    expect(event.detail.id).to.equal('def-1');
    expect(el.open).to.equal(false);
    // The success toast names what is now counted.
    const toast = Array.from(document.querySelectorAll('sl-alert')).pop();
    expect(toast?.textContent).to.contain('Counting send_email calls');
  });

  it('patches the definition it was opened on', async () => {
    // Protects edit mode: a save from Settings updates in place (rejects a
    // second definition created by editing the first).
    const writes = stubApi();
    const el = await fixture<OutcomeDefinitionDialog>(
      html`<outcome-definition-dialog
        .definition=${stored()}
        open
      ></outcome-definition-dialog>`
    );
    await waitUntil(() => field(el, 'name')?.value === 'Invoices sent');
    await (el as any).save();
    expect(writes.map((w) => `${w.method} ${w.path}`)).to.deep.equal([
      'PATCH /api/v1/outcomes/definitions/def-1',
    ]);
    expect(writes[0].body.matcher.argument_filters).to.deep.equal({
      template: 'invoice',
    });
  });

  it('does not post a form that fails its field rules', async () => {
    // Protects client-side validation: an empty required name stays in the
    // dialog (rejects a POST that only surfaces the server's 422).
    const writes = stubApi();
    const el = await fixture<OutcomeDefinitionDialog>(
      html`<outcome-definition-dialog open></outcome-definition-dialog>`
    );
    await el.updateComplete;
    await (el as any).save();
    expect(writes).to.deep.equal([]);
    expect(el.open).to.equal(true);
  });

  it('warns that per-argument counting has no history', async () => {
    // Protects the history note for an arg: dedupe key with no filter
    // checked (rejects learning it only from Settings after saving).
    stubApi();
    const el = await fixture<OutcomeDefinitionDialog>(
      html`<outcome-definition-dialog
        auditEventId="audit-1"
        open
      ></outcome-definition-dialog>`
    );
    await waitUntil(() => field(el, 'tool')?.value === 'send_email');
    (el as any).set('dedupeKey', 'arg:template');
    await el.updateComplete;
    expect(
      el
        .shadowRoot!.querySelector('[data-testid="history-note"]')!
        .textContent!.trim()
    ).to.equal(ARGUMENT_COUNT_NOTE);
  });

  it('lets an edit change the matcher type and fixes it only from the feed', async () => {
    // Protects the type select: editable when editing, as the API allows
    // (rejects a lock the UI never explains).
    stubApi();
    const el = await fixture<OutcomeDefinitionDialog>(
      html`<outcome-definition-dialog
        .definition=${stored()}
        open
      ></outcome-definition-dialog>`
    );
    await waitUntil(() => field(el, 'name')?.value === 'Invoices sent');
    expect(field(el, 'matcher-type').disabled).to.equal(false);
  });
});
