import { expect, fixture, html, oneEvent } from '@open-wc/testing';
import { setViewport } from '@web/test-runner-commands';
import './work-case';
import { CHAIN_LABELS, type WorkCase } from './work-case';
import type { CaseRecord } from '../work-case-api';

const record: CaseRecord = {
  retention_days: 365,
  retention_class: 'approvals',
  can_open: true,
  events: [],
  more: false,
  missing: false,
  href: '/console/audit?approval_id=req-1',
};

const links = [
  {
    kind: 'agent',
    id: 'a-1',
    label: 'Example agent',
    href: '/console/agents/a-1',
  },
  {
    kind: 'rule',
    id: 'r-1',
    label: 'Refunds over 100',
    href: '/console/rules',
  },
];

function labels(el: WorkCase): string[] {
  return [...el.shadowRoot!.querySelectorAll('.step .eyebrow')].map((node) =>
    node.textContent!.trim()
  );
}

describe('work-case', () => {
  afterEach(async () => {
    await setViewport({ width: 1440, height: 900 });
  });

  it('paints the chain labels, title and chip slots before any data', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="approval"
        crumb="Inbox"
        crumbHref="/console/approvals"
        loading
      ></work-case>`
    );
    expect(labels(el)).to.deep.equal(CHAIN_LABELS.approval);
    expect(el.shadowRoot!.querySelector('h1 .stroke')).to.exist;
    expect(el.shadowRoot!.querySelector('.facts .stroke')).to.exist;
    expect(el.shadowRoot!.querySelector('sl-spinner')).not.to.exist;
    expect(
      el.shadowRoot!.querySelector('.crumb a')!.getAttribute('href')
    ).to.equal('/console/approvals');
  });

  it('keeps the approval and run step order and ends with the record line', async () => {
    for (const kind of ['approval', 'run'] as const) {
      const steps = CHAIN_LABELS[kind]
        .filter((label) => label !== 'Record')
        .map((label) => ({ id: label, label, body: label + ' body' }));
      const el = await fixture<WorkCase>(
        html`<work-case
          kind=${kind}
          heading="A case"
          chip="Held"
          chipTone="warn"
          .steps=${steps}
          .record=${record}
        ></work-case>`
      );
      expect(labels(el)).to.deep.equal(CHAIN_LABELS[kind]);
      const recordLine = el.shadowRoot!.querySelector('[data-step="record"]')!;
      expect(recordLine.textContent).to.include('Kept 365 days');
      expect(recordLine.querySelector('a')!.getAttribute('href')).to.equal(
        '/console/audit?approval_id=req-1'
      );
      expect(el.shadowRoot!.querySelectorAll('sl-badge')).to.have.length(1);
    }
  });

  it('draws no chain on a session and offers a slot for the reader', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="session"
        heading="Check refund retries"
        chip="Live"
        .record=${record}
      >
        <div slot="reader" id="reader">turns</div>
      </work-case>`
    );
    expect(el.shadowRoot!.querySelector('.chain')).not.to.exist;
    const slot = el.shadowRoot!.querySelector<HTMLSlotElement>(
      'slot[name="reader"]'
    )!;
    expect(slot.assignedElements()[0]!.id).to.equal('reader');
    el.loading = true;
    await el.updateComplete;
    expect(
      el.shadowRoot!.querySelectorAll('[data-skeleton-row]')
    ).to.have.length(3);
    el.loading = false;
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-skeleton-row]')).to.equal(null);
    expect(
      el.shadowRoot!.querySelector('[data-testid="record-line"]')!.textContent
    ).to.include('Kept 365 days');
  });

  it('says when nothing names the case and when the record needs audit access', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="x"
        .record=${{ ...record, missing: true }}
      ></work-case>`
    );
    expect(el.shadowRoot!.textContent).to.include(
      'No audit events name this case yet.'
    );
    el.record = { ...record, can_open: false, href: null };
    await el.updateComplete;
    expect(el.shadowRoot!.querySelector('[data-testid="record-link"]')).not.to
      .exist;
    expect(el.shadowRoot!.textContent).to.include('Audit log access is needed');
  });

  it('lists the visible objects on the right and folds them below 1100 px', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case kind="approval" heading="x" .links=${links}></work-case>`
    );
    const side = el.shadowRoot!.querySelector('[data-testid="in-this-case"]')!;
    expect(side.tagName).to.equal('SECTION');
    expect(
      [...side.querySelectorAll('a')].map((a) => a.textContent!.trim())
    ).to.deep.equal(['Example agent', 'Refunds over 100']);

    await setViewport({ width: 820, height: 900 });
    const medium = await fixture<WorkCase>(
      html`<work-case kind="approval" heading="x" .links=${links}></work-case>`
    );
    const folded = medium.shadowRoot!.querySelector(
      '[data-testid="in-this-case"]'
    )!;
    expect(folded.tagName).to.equal('DETAILS');
    expect((folded as HTMLDetailsElement).open).to.be.false;
  });

  it('uses 44 px targets below 768 px', async () => {
    await setViewport({ width: 390, height: 844 });
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="x"
        crumb="Runs"
        crumbHref="/console/runs"
        .links=${links}
        .tabs=${[
          { id: 'timeline', label: 'Timeline' },
          { id: 'logs', label: 'Logs' },
        ]}
        tab="timeline"
      ></work-case>`
    );
    const summary = el.shadowRoot!.querySelector('details.side > summary')!;
    expect(summary.getBoundingClientRect().height).to.be.at.least(44);
    const tab = el.shadowRoot!.querySelector('nav.tabs button')!;
    expect(tab.getBoundingClientRect().height).to.be.at.least(44);
  });

  it('moves between tabs by keyboard and reports the choice', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="run"
        heading="x"
        tab="timeline"
        .tabs=${[
          { id: 'timeline', label: 'Timeline' },
          { id: 'output', label: 'Output' },
          { id: 'logs', label: 'Logs' },
        ]}
      ></work-case>`
    );
    const first = el.shadowRoot!.querySelector<HTMLButtonElement>(
      '[data-tab="timeline"]'
    )!;
    first.focus();
    const event = oneEvent(el, 'case-tab');
    first.dispatchEvent(
      new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true })
    );
    expect((await event).detail.tab).to.equal('logs');
    await el.updateComplete;
    expect(el.shadowRoot!.activeElement?.getAttribute('data-tab')).to.equal(
      'logs'
    );
    expect(el.shadowRoot!.querySelector('.chain')).not.to.exist;
  });

  it('shows no access without any case data and an error with retry', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case
        kind="approval"
        crumb="Inbox"
        noAccess="This request is unavailable to you."
      ></work-case>`
    );
    expect(el.shadowRoot!.querySelector('h1')!.textContent).to.equal(
      'This request is unavailable to you.'
    );
    expect(el.shadowRoot!.querySelector('.chain')).not.to.exist;

    let retried = 0;
    const failed = await fixture<WorkCase>(
      html`<work-case
        kind="approval"
        heading="x"
        error="The latest decision is unavailable."
        .retry=${() => retried++}
      ></work-case>`
    );
    failed
      .shadowRoot!.querySelector<HTMLButtonElement>('[role="alert"] button')!
      .click();
    expect(retried).to.equal(1);
  });

  it('focuses its title for focus return', async () => {
    const el = await fixture<WorkCase>(
      html`<work-case kind="run" heading="A run"></work-case>`
    );
    el.focusHeading();
    expect(el.shadowRoot!.activeElement?.tagName).to.equal('H1');
  });
});
